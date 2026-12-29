import { obj, strings, text, type Obj } from '@/lib/values';

export type MinResolution = 'any' | '720p' | '1080p' | '2160p';
export type DedupMode = 'upgrade' | 'first' | 'off';
export type MediaType = 'movie' | 'tv';
export type ProxyMode = 'inherit' | 'proxy' | 'direct';

export interface SiteConfig {
  enabled: boolean;
  poll_enabled: boolean;
  search_enabled: boolean;
  proxy_mode: ProxyMode;
  base_url: string;
  media_types: MediaType[];
}

export const MIN_RESOLUTION_OPTIONS: { value: MinResolution; label: string }[] = [
  { value: 'any', label: '不限清晰度' },
  { value: '720p', label: '至少 720p' },
  { value: '1080p', label: '至少 1080p（推荐）' },
  { value: '2160p', label: '仅 4K / 2160p' },
];

export const DEDUP_MODE_OPTIONS: { value: DedupMode; label: string }[] = [
  { value: 'upgrade', label: '高配递进（有更优版本时放行晋级，推荐）' },
  { value: 'first', label: '仅推首条（同剧同集只推首次出现）' },
  { value: 'off', label: '不过滤重复版本' },
];

export const PROXY_MODE_OPTIONS: { value: ProxyMode; label: string }[] = [
  { value: 'inherit', label: '跟随全局代理开关' },
  { value: 'proxy', label: '强制走系统代理' },
  { value: 'direct', label: '强制直连（不走代理）' },
];

/** 主仓零硬编码内置站点，全部由用户通过 YAML 按需导入。 */
export const KNOWN_SITES: { id: string; label: string; defaultUrl: string; description: string }[] = [];

export function boolVal(value: unknown, fallback: boolean): boolean {
  return typeof value === 'boolean' ? value : fallback;
}

export function parseProxyMode(value: unknown, fallback: ProxyMode = 'inherit'): ProxyMode {
  const s = text(value).trim().toLowerCase();
  if (s === 'proxy' || s === 'direct' || s === 'inherit') return s;
  return fallback;
}

export function parseSiteConfig(
  section: Obj,
  siteId: string,
  defaultUrl: string,
  defaults?: {
    enabled?: boolean;
    poll_enabled?: boolean;
    search_enabled?: boolean;
    proxy_mode?: ProxyMode;
    media_types?: MediaType[];
  },
): SiteConfig {
  const sites = obj(section.sites);
  const raw = obj(sites[siteId]);
  const rawTypes = strings(raw.media_types).filter((t): t is MediaType => t === 'movie' || t === 'tv');
  const fallbackEnabled = defaults?.enabled ?? true;
  const enabled = boolVal(raw.enabled, fallbackEnabled);
  return {
    enabled,
    poll_enabled: boolVal(raw.poll_enabled, defaults?.poll_enabled ?? enabled),
    search_enabled: boolVal(raw.search_enabled, defaults?.search_enabled ?? true),
    proxy_mode: parseProxyMode(raw.proxy_mode, defaults?.proxy_mode ?? 'inherit'),
    base_url: text(raw.base_url).trim() || defaultUrl,
    media_types: rawTypes.length ? rawTypes : (defaults?.media_types?.length ? defaults.media_types : ['movie', 'tv']),
  };
}

export function parseKeywordsText(raw: string): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const part of raw.split(/[,，\n]+/)) {
    const cleaned = part.trim();
    if (!cleaned) continue;
    const key = cleaned.toLowerCase();
    if (!seen.has(key)) {
      seen.add(key);
      out.push(cleaned);
    }
  }
  return out;
}

export function webSourcesFlowNote(section: Obj): string | undefined {
  const sites = obj(section.sites);
  const enabledIds = Object.entries(sites)
    .filter(([, v]) => v && typeof v === 'object' && !Array.isArray(v) && (v as Obj).enabled !== false)
    .map(([k]) => k);
  const interval = typeof section.poll_interval_minutes === 'number' ? section.poll_interval_minutes : 15;
  if (!enabledIds.length) return '按 YAML 自定义站点';
  return interval > 0 ? `${enabledIds.length} 个站点 · 每 ${interval} 分钟轮询` : `${enabledIds.length} 个站点 · 仅手动抓取`;
}
