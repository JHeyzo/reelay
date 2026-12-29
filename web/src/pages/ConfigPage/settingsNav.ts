/** 设置页精简导航配置：极简总控 + 4 大清晰分组，支持动态外部资源插件分组与兼容历史 URL 参数。 */
import {
  Clapperboard, FolderCog, Globe, HardDrive, Radio, SlidersHorizontal, Sparkles,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import type { IExtensionCatalog, ISecretStatus } from '@/lib/types';
import { obj, text, type Obj } from '@/lib/values';
import { countTelegramChannels } from './presets';

export type StaticSettingsSectionId =
  | 'channel_tg'
  | 'channel_bt'
  | 'storage_115'
  | 'organizer'
  | 'media_server'
  | 'ai_proxy'
  | 'appearance_system';

export type SettingsSectionId = StaticSettingsSectionId | `ext:${string}`;

export interface SettingsNavItem {
  id: SettingsSectionId;
  label: string;
  subtitle: string;
  icon: LucideIcon;
  dirtyPaths: string[];
}

export interface SettingsNavGroup {
  id: 'channels' | 'storage' | 'external' | 'system';
  title: string;
  items: SettingsNavItem[];
}

export const SETTINGS_GROUPS: SettingsNavGroup[] = [
  {
    id: 'channels',
    title: '全部资源渠道',
    items: [
      {
        id: 'channel_tg',
        label: 'Telegram 频道',
        subtitle: '频道监听、账号登录与控制 Bot',
        icon: Radio,
        dirtyPaths: ['sources', 'telegram'],
      },
      {
        id: 'channel_bt',
        label: '网页资源站',
        subtitle: '自定义影视站与源仓链接导入',
        icon: Globe,
        dirtyPaths: ['plugins.web_sources', 'sources'],
      },
    ],
  },
  {
    id: 'storage',
    title: '网盘与整理',
    items: [
      {
        id: 'storage_115',
        label: '115 网盘',
        subtitle: '扫码登录、保存目录与限速',
        icon: HardDrive,
        dirtyPaths: ['save_dirs', 'p115', 'defaults', 'forward'],
      },
      {
        id: 'organizer',
        label: '文件自动整理',
        subtitle: '按分类重命名归档与本地影视库去重',
        icon: FolderCog,
        dirtyPaths: ['plugins.organizer', 'plugins.local_library'],
      },
    ],
  },
  {
    id: 'external',
    title: '外部服务',
    items: [
      {
        id: 'media_server',
        label: '媒体服务器与联动',
        subtitle: 'Jellyfin / Emby、MoviePilot STRM 同步与落地核验',
        icon: Clapperboard,
        dirtyPaths: ['media_server', 'downstream'],
      },
      {
        id: 'ai_proxy',
        label: 'AI / TMDB 与代理',
        subtitle: '大模型识别、TMDB 元数据与网络代理',
        icon: Sparkles,
        dirtyPaths: ['llm', 'tmdb', 'proxy'],
      },
    ],
  },
  {
    id: 'system',
    title: '外观与运维',
    items: [
      {
        id: 'appearance_system',
        label: '外观、日志与系统',
        subtitle: '主题外观、运行日志、更新与专家参数',
        icon: SlidersHorizontal,
        dirtyPaths: ['approval', 'ai', 'release', 'runtime', 'plugins'],
      },
    ],
  },
];

export const ALL_SETTINGS_ITEMS: SettingsNavItem[] = SETTINGS_GROUPS.flatMap((g) => g.items);

export const DEFAULT_DESKTOP_SECTION: SettingsSectionId = 'channel_tg';

const VALID_IDS = new Set<string>(ALL_SETTINGS_ITEMS.map((i) => i.id));

/** 解析 URL 查询参数（兼容 ?section=、动态 ?section=ext:<plugin> 与历史 ?tab= / ?channel= 跳转）。 */
export function resolveRequestedSection(searchParams: URLSearchParams): SettingsSectionId | null {
  const sec = searchParams.get('section');
  if (sec) {
    if (VALID_IDS.has(sec)) return sec as SettingsSectionId;
    if (sec.startsWith('ext:') && sec.length > 4) return sec as SettingsSectionId;
    if (sec === 'channel_yysub') return 'ext:yysub';
    if (sec === 'local_library') return 'organizer';
    if (sec === 'services' || sec === 'proxy') return 'ai_proxy';
    if (sec === 'advanced_system' || sec === 'rules' || sec === 'appearance' || sec === 'plugins_more' || sec === 'system') {
      return 'appearance_system';
    }
  }

  const tab = searchParams.get('tab');
  const channel = searchParams.get('channel');
  if (!tab && !channel) return null;

  if (tab === 'sources' || tab === 'channels') {
    if (channel === 'btbtla' || channel === 'web_sources') return 'channel_bt';
    if (channel === 'yysub') return 'ext:yysub';
    return 'channel_tg';
  }
  if (tab === 'telegram') return 'channel_tg';
  if (tab === 'yysub') return 'ext:yysub';
  if (tab === 'connections' || tab === 'storage' || tab === 'common') return 'storage_115';
  if (tab === 'organizer' || tab === 'local_library') return 'organizer';
  if (tab === 'media_server') return 'media_server';
  if (tab === 'services' || tab === 'proxy') return 'ai_proxy';
  if (tab === 'advanced' || tab === 'appearance' || tab === 'system') {
    return 'appearance_system';
  }
  return DEFAULT_DESKTOP_SECTION;
}

export interface SectionStatus {
  label: string;
  tone: 'ok' | 'warn' | 'off';
}

/** 统一解析 115 网盘连接状态（后端 AuthState.ACTIVE 上报为 active）。 */
export function resolveP115Status(conn?: { status?: string; configured?: boolean } | null): SectionStatus {
  const status = conn?.status ?? '';
  if (status === 'active' || status === 'connected' || status === 'ok' || status === 'running') {
    return { label: '已连接', tone: 'ok' };
  }
  if (status === 'expired') {
    return { label: '凭证已失效', tone: 'warn' };
  }
  if (status === 'error' || status === 'failed' || status === 'disconnected') {
    return { label: '连接异常', tone: 'warn' };
  }
  if (conn?.configured) {
    return { label: '已登录', tone: 'ok' };
  }
  return { label: '待登录', tone: 'warn' };
}

/** 从扩展目录和配置中解析网页资源站的真实已加载/已启用站点数。 */
export function resolveWebSourcesCounts(config: Obj, catalog?: IExtensionCatalog | null): { total: number; enabled: number } {
  const wsExt = catalog?.events?.find((e) => e.name === 'web_sources');
  const summary = wsExt?.summary;
  if (summary && typeof summary.total === 'number' && typeof summary.enabled === 'number') {
    return { total: summary.total, enabled: summary.enabled };
  }
  const sites = obj(obj(obj(config.plugins).web_sources).sites);
  const entries = Object.values(sites).filter((v) => v && typeof v === 'object' && !Array.isArray(v)) as Obj[];
  return {
    total: entries.length,
    enabled: entries.filter((s) => s.enabled !== false).length,
  };
}

/** 计算每个设置项的紧凑状态文案。 */
export function getSectionStatus(
  id: SettingsSectionId,
  config: Obj,
  secrets: ISecretStatus,
  p115Conn?: { status?: string; configured?: boolean } | null,
  catalog?: IExtensionCatalog | null,
): SectionStatus | null {
  const plugins = obj(config.plugins);
  if (id.startsWith('ext:')) {
    const extName = id.slice(4);
    const ext = [...(catalog?.events ?? []), ...(catalog?.hooks ?? [])].find((e) => e.name === extName);
    const sec = obj(plugins[extName]);
    const on = typeof sec.enabled === 'boolean' ? sec.enabled : Boolean(ext?.enabled);
    if (!on) return { label: '已关闭', tone: 'off' };
    const missingSecret = (ext?.secrets ?? []).some((s) => !secrets[s.key]?.set);
    return missingSecret ? { label: '待填凭证', tone: 'warn' } : { label: '已开启', tone: 'ok' };
  }
  switch (id) {
    case 'channel_tg': {
      const count = countTelegramChannels(config);
      const hasApi = Boolean(secrets.tg_api_id?.set && secrets.tg_api_hash?.set);
      if (count > 0 && hasApi) return { label: `${count} 个频道`, tone: 'ok' };
      if (count > 0) return { label: `${count} 个 · 待登账号`, tone: 'warn' };
      return { label: '未添加', tone: 'off' };
    }
    case 'channel_bt': {
      const ws = obj(plugins.web_sources);
      if (ws.enabled !== true) return { label: '已关闭', tone: 'off' };
      const counts = resolveWebSourcesCounts(config, catalog);
      if (counts.total === 0) return { label: '未添加站点', tone: 'warn' };
      return { label: `${counts.enabled} 个站点`, tone: 'ok' };
    }
    case 'storage_115': {
      const p115 = resolveP115Status(p115Conn);
      const dirCount = Object.values(obj(config.save_dirs)).filter((v) => typeof v === 'string' && v.trim() && v.trim() !== '0').length;
      if (p115.tone === 'ok') return { label: dirCount > 0 ? `${p115.label} · ${dirCount} 目录` : p115.label, tone: 'ok' };
      return p115;
    }
    case 'organizer': {
      const orgOn = obj(plugins.organizer).enabled !== false;
      const localOn = obj(plugins.local_library).enabled === true;
      if (orgOn && localOn) return { label: '整理 + 去重', tone: 'ok' };
      if (orgOn) return { label: '已开启', tone: 'ok' };
      return { label: '已关闭', tone: 'off' };
    }
    case 'media_server': {
      const ms = obj(config.media_server);
      const enabled = ms.enabled === true;
      const hasUrl = Boolean(text(ms.base_url || ms.url).trim());
      const hasKey = Boolean(secrets.media_server_api_key?.set);
      if (!enabled) return { label: '未开启', tone: 'off' };
      if (hasUrl && hasKey) {
        const typeLabel = text(ms.type).toLowerCase() === 'emby' ? 'Emby' : 'Jellyfin';
        return { label: `${typeLabel} 已接入`, tone: 'ok' };
      }
      return { label: '待填凭证', tone: 'warn' };
    }
    case 'ai_proxy': {
      const hasProxy = Boolean(text(obj(config.proxy).url).trim());
      const hasAi = Boolean(secrets.llm_api_key?.set);
      const hasTmdb = Boolean(secrets.tmdb_api_key?.set);
      const parts = [hasAi ? 'AI' : '', hasTmdb ? 'TMDB' : '', hasProxy ? '代理' : ''].filter(Boolean);
      if (parts.length > 0) return { label: `${parts.join('/')} 已配`, tone: 'ok' };
      return { label: '未配置', tone: 'off' };
    }
    case 'appearance_system':
      return null;
    default:
      return null;
  }
}
