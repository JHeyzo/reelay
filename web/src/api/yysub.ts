import type { ITaskDetail } from '@/lib/types';
import { get, post, query } from './request';

export interface IYysubSummary {
  rid: string;
  title: string;
  original_title: string;
  year: number | null;
  category: string;
  poster: string;
  episode_hint: string;
  published_at: number | null;
  updated_at: number | null;
}

export interface IYysubItem {
  item_id: string;
  format: string;
  season: number | null;
  episode: number | null;
  name: string;
  size: string;
  has_magnet: boolean;
  has_ed2k: boolean;
}

export interface IYysubResource {
  rid: string;
  title: string;
  category: string;
  status_text: string;
  restricted: boolean;
  seasons: number[];
  formats: string[];
  items: IYysubItem[];
  detail?: {
    rid?: string;
    title?: string;
    original_title?: string;
    year?: number | null;
    imdb_id?: string;
    category?: string;
  };
}

export interface IYysubTestResult {
  ok: boolean;
  uid: string;
  nickname: string;
  group_name: string;
}

export interface IYysubStatus {
  enabled: boolean;
  cookie_set: boolean;
  config: Record<string, unknown>;
  health: Record<string, unknown>;
  mapped_subscriptions: number;
  seen_count: number;
}

export interface IYysubPollResult {
  status: string;
  checked: number;
  emitted: number;
  account?: IYysubTestResult;
  last_poll_at?: number;
}

export const yysubApi = {
  status: () => get<IYysubStatus>('yysub/status'),
  test: (body?: { cookie?: string; base_url?: string; use_proxy?: boolean }) =>
    post<IYysubTestResult>('yysub/test', body ?? {}),
  search: (q: string) => get<{ items: IYysubSummary[] }>(`yysub/search${query({ q })}`),
  resource: (rid: string) => get<IYysubResource>(`yysub/resource/${encodeURIComponent(rid)}`),
  submit: (rid: string, itemIds: string[], options?: { saveDirAlias?: string; season?: number | null }) =>
    post<ITaskDetail>('yysub/submit', {
      rid,
      item_ids: itemIds,
      save_dir_alias: options?.saveDirAlias || null,
      season: options?.season ?? null,
    }),
  pollNow: () => post<IYysubPollResult>('yysub/poll-now', {}),
};
