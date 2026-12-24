/** 设置页精简导航配置（方案 B：极简总控 + 统一渠道 + 6 大核心子页，完整兼容全部旧版 URL 参数）。 */
import {
  FolderCog, Globe, HardDrive, Radio, SlidersHorizontal, Tv,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import type { ISecretStatus } from '@/lib/types';
import { obj, text, type Obj } from '@/lib/values';
import { countTelegramChannels } from './presets';

export type SettingsSectionId =
  | 'channel_tg'
  | 'channel_bt'
  | 'channel_yysub'
  | 'storage_115'
  | 'organizer'
  | 'advanced_system';

export interface SettingsNavItem {
  id: SettingsSectionId;
  label: string;
  subtitle: string;
  icon: LucideIcon;
  dirtyPaths: string[];
}

export interface SettingsNavGroup {
  id: 'channels' | 'storage' | 'system';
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
        label: 'BT影视 (btbtla)',
        subtitle: '免登录定时抓磁力、画质优选与保存目录',
        icon: Globe,
        dirtyPaths: ['plugins.web_sources', 'sources'],
      },
      {
        id: 'channel_yysub',
        label: 'YYSUB 字幕组',
        subtitle: 'Cookie 巡检更新、画质偏好与保存目录',
        icon: Tv,
        dirtyPaths: ['yysub', 'sources'],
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
        subtitle: '扫码登录、保存目录映射与请求限速',
        icon: HardDrive,
        dirtyPaths: ['save_dirs', 'p115'],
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
    id: 'system',
    title: '高级与系统',
    items: [
      {
        id: 'advanced_system',
        label: '高级与系统',
        subtitle: 'Jellyfin 观看记录、AI / TMDB、代理、外观与日志更新',
        icon: SlidersHorizontal,
        dirtyPaths: ['media_server', 'llm', 'tmdb', 'proxy', 'defaults', 'approval', 'ai', 'release', 'forward', 'runtime', 'plugins'],
      },
    ],
  },
];

export const ALL_SETTINGS_ITEMS: SettingsNavItem[] = SETTINGS_GROUPS.flatMap((g) => g.items);

export const DEFAULT_DESKTOP_SECTION: SettingsSectionId = 'channel_tg';

const VALID_IDS = new Set<string>(ALL_SETTINGS_ITEMS.map((i) => i.id));

/** 解析 URL 查询参数（完整兼容 ?section= 与全部历史 ?tab= / ?channel= 跳转）。 */
export function resolveRequestedSection(searchParams: URLSearchParams): SettingsSectionId | null {
  const sec = searchParams.get('section');
  if (sec) {
    if (VALID_IDS.has(sec)) return sec as SettingsSectionId;
    if (sec === 'local_library') return 'organizer';
    if (sec === 'rules' || sec === 'services' || sec === 'proxy' || sec === 'appearance' || sec === 'plugins_more' || sec === 'system') {
      return 'advanced_system';
    }
  }

  const tab = searchParams.get('tab');
  const channel = searchParams.get('channel');
  if (!tab && !channel) return null;

  if (tab === 'sources' || tab === 'channels') {
    if (channel === 'btbtla') return 'channel_bt';
    if (channel === 'yysub') return 'channel_yysub';
    return 'channel_tg';
  }
  if (tab === 'telegram') return 'channel_tg';
  if (tab === 'yysub') return 'channel_yysub';
  if (tab === 'connections' || tab === 'storage' || tab === 'common') return 'storage_115';
  if (tab === 'organizer' || tab === 'local_library') return 'organizer';
  if (tab === 'advanced' || tab === 'services' || tab === 'proxy' || tab === 'appearance' || tab === 'system') {
    return 'advanced_system';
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

/** 计算每个设置项的紧凑状态文案。 */
export function getSectionStatus(
  id: SettingsSectionId,
  config: Obj,
  secrets: ISecretStatus,
  p115Conn?: { status?: string; configured?: boolean } | null,
): SectionStatus | null {
  const plugins = obj(config.plugins);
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
      const bt = obj(ws.btbtla);
      const enabled = ws.enabled === true && bt.enabled !== false;
      if (!enabled) return { label: '已关闭', tone: 'off' };
      const mins = Number(bt.interval_minutes ?? ws.interval_minutes ?? 30);
      return { label: `每 ${mins} 分钟`, tone: 'ok' };
    }
    case 'channel_yysub': {
      const yy = obj(config.yysub);
      if (yy.enabled !== true) return { label: '已关闭', tone: 'off' };
      return secrets.yysub_cookie?.set
        ? { label: '已开启', tone: 'ok' }
        : { label: '待填 Cookie', tone: 'warn' };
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
    case 'advanced_system': {
      const hasProxy = Boolean(text(obj(config.proxy).url).trim());
      const hasAi = Boolean(secrets.llm_api_key?.set);
      if (hasAi || hasProxy) return { label: hasProxy ? 'AI / 代理已配' : 'AI 已配置', tone: 'ok' };
      return null;
    }
    default:
      return null;
  }
}
