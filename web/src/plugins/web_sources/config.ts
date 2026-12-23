import { obj, strings, text, type Obj } from '@/lib/values';

export type MinResolution = 'any' | '720p' | '1080p' | '2160p';
export type DedupMode = 'upgrade' | 'first' | 'off';
export type MediaType = 'movie' | 'tv';

export interface SiteConfig {
  enabled: boolean;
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

export const KNOWN_SITES: { id: string; label: string; defaultUrl: string; description: string }[] = [
  {
    id: 'btbtla',
    label: 'BT影视 (btbtla.com)',
    defaultUrl: 'https://www.btbtla.com',
    description: '实时更新流 /tt/gxlist.html → 详情页磁力提取，免登录。',
  },
];

export function boolVal(value: unknown, fallback: boolean): boolean {
  return typeof value === 'boolean' ? value : fallback;
}

export function parseSiteConfig(section: Obj, siteId: string, defaultUrl: string): SiteConfig {
  const sites = obj(section.sites);
  const raw = obj(sites[siteId]);
  const rawTypes = strings(raw.media_types).filter((t): t is MediaType => t === 'movie' || t === 'tv');
  return {
    enabled: boolVal(raw.enabled, true),
    base_url: text(raw.base_url).trim() || defaultUrl,
    media_types: rawTypes.length ? rawTypes : ['movie', 'tv'],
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
  const enabledSites = KNOWN_SITES.filter((site) => parseSiteConfig(section, site.id, site.defaultUrl).enabled);
  const interval = typeof section.poll_interval_minutes === 'number' ? section.poll_interval_minutes : 15;
  if (!enabledSites.length) return '未启用任何站点';
  const names = enabledSites.map((s) => s.id).join('、');
  return interval > 0 ? `${names} · 每 ${interval} 分钟轮询` : `${names} · 仅手动抓取`;
}
