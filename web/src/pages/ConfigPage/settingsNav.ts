/** 设置页 4 大场景分组导航、实时状态摘要与旧路由参数兼容映射。 */
import {
  FolderSync, Globe, HardDrive, Palette, Puzzle, Radio, ShieldCheck, SlidersHorizontal, Sparkles, Tv, Wifi,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import type { IConnection, ISecretStatus } from '@/lib/types';
import { obj, rows, text, type Obj } from '@/lib/values';
import { webSourcesFlowNote } from '@/plugins/web_sources/config';

export type SettingsSectionId =
  | 'channel_tg'
  | 'channel_bt'
  | 'channel_yysub'
  | 'storage_115'
  | 'rules_quality'
  | 'organizer'
  | 'local_library'
  | 'ai_tmdb'
  | 'proxy'
  | 'appearance'
  | 'plugins_more'
  | 'system';

export interface SettingsNavItem {
  id: SettingsSectionId;
  label: string;
  subtitle: string;
  icon: LucideIcon;
  /** 对应 CONFIG_SECTIONS 或路径前缀，用于显示未保存小黄点。 */
  dirtyPaths: string[];
}

export interface SettingsNavGroup {
  id: string;
  title: string;
  items: SettingsNavItem[];
}

export const DEFAULT_DESKTOP_SECTION: SettingsSectionId = 'channel_tg';

export const SETTINGS_GROUPS: SettingsNavGroup[] = [
  {
    id: 'channels',
    title: '资源渠道',
    items: [
      {
        id: 'channel_tg',
        label: 'Telegram 群组与 Bot',
        subtitle: '监听群组规则、TG 账号登录与控制 Bot',
        icon: Radio,
        dirtyPaths: ['sources', 'telegram'],
      },
      {
        id: 'channel_bt',
        label: 'BT影视 (btbtla)',
        subtitle: '免登录定时抓磁力、三层异步优选',
        icon: Globe,
        dirtyPaths: ['plugins.web_sources'],
      },
      {
        id: 'channel_yysub',
        label: 'YYSUB (人人影视)',
        subtitle: 'Cookie 巡检更新、订阅反查与搜剧',
        icon: Tv,
        dirtyPaths: ['yysub'],
      },
    ],
  },
  {
    id: 'storage_rules',
    title: '网盘与整理',
    items: [
      {
        id: 'storage_115',
        label: '115 网盘与保存目录',
        subtitle: '扫码登录、请求限速、默认目录与转发',
        icon: HardDrive,
        dirtyPaths: ['p115', 'save_dirs', 'defaults.approval_mode', 'defaults.bot_notify', 'defaults.subscriptions_only', 'defaults.save_to', 'defaults.preferences', 'forward'],
      },
      {
        id: 'rules_quality',
        label: '自动规则与画质偏好',
        subtitle: '字幕 / 4K / HDR 优先级、确认超时与 AI 辅助',
        icon: SlidersHorizontal,
        dirtyPaths: ['release', 'approval', 'ai', 'defaults.confidence_threshold', 'defaults.llm_response_format'],
      },
      {
        id: 'organizer',
        label: '文件重命名整理',
        subtitle: '入库自动按影视库规范重命名与二级分类',
        icon: FolderSync,
        dirtyPaths: ['plugins.organizer'],
      },
      {
        id: 'local_library',
        label: '本地库去重',
        subtitle: '扫描本地影视文件与 STRM，避免重复转存',
        icon: HardDrive,
        dirtyPaths: ['plugins.local_library'],
      },
    ],
  },
  {
    id: 'services',
    title: '辅助服务',
    items: [
      {
        id: 'ai_tmdb',
        label: 'AI 与 TMDB',
        subtitle: '大模型识别解析与 TMDB 海报/剧集补全',
        icon: Sparkles,
        dirtyPaths: ['llm', 'tmdb'],
      },
      {
        id: 'proxy',
        label: '网络代理',
        subtitle: 'HTTP / SOCKS5 代理地址与分服务开关',
        icon: Wifi,
        dirtyPaths: ['proxy'],
      },
    ],
  },
  {
    id: 'system',
    title: '系统与外观',
    items: [
      {
        id: 'appearance',
        label: '外观主题',
        subtitle: '深浅色模式与毛玻璃背景效果',
        icon: Palette,
        dirtyPaths: [],
      },
      {
        id: 'plugins_more',
        label: '日报与更多插件',
        subtitle: '每日日报、追更缺集检查与扩展能力',
        icon: Puzzle,
        dirtyPaths: ['plugins.daily_report', 'plugins.episode_tracker', 'plugins.update_check', 'plugins.share_probe', 'plugins.tmdb_enrich', 'plugins.telegraph_links', 'plugins.failure_explainer'],
      },
      {
        id: 'system',
        label: '安全、日志与运维',
        subtitle: '登录密码、运行日志、统计报表与版本更新',
        icon: ShieldCheck,
        dirtyPaths: ['runtime'],
      },
    ],
  },
];

export const ALL_SETTINGS_ITEMS: SettingsNavItem[] = SETTINGS_GROUPS.flatMap((g) => g.items);

const VALID_SECTIONS = new Set<string>(ALL_SETTINGS_ITEMS.map((item) => item.id));

/** 解析 URL 查询参数到目标子页（兼容旧的 ?tab=... 与 ?channel=... 参数）；返回 null 表示未指定子页（手机端展示分组目录）。 */
export function resolveRequestedSection(search: URLSearchParams): SettingsSectionId | null {
  const sec = search.get('section');
  if (sec && VALID_SECTIONS.has(sec)) return sec as SettingsSectionId;

  const tab = search.get('tab');
  const channel = search.get('channel');
  if (!tab) return null;

  if (tab === 'sources') {
    if (channel === 'btbtla') return 'channel_bt';
    if (channel === 'yysub') return 'channel_yysub';
    return 'channel_tg';
  }
  const legacyMap: Record<string, SettingsSectionId> = {
    common: 'storage_115',
    connections: 'storage_115',
    advanced: 'rules_quality',
    services: 'ai_tmdb',
    telegram: 'channel_tg',
    yysub: 'channel_yysub',
    proxy: 'proxy',
    system: 'system',
    appearance: 'appearance',
  };
  return legacyMap[tab] ?? null;
}

export interface SectionStatusBadge {
  text: string;
  tone: 'ok' | 'warn' | 'off';
}

/** 为每一行设置项生成实时状态胶囊文案，进设置一眼看到配置完备度。 */
export function getSectionStatus(
  id: SettingsSectionId,
  ctx: { config: Obj; connections: Record<string, IConnection>; secrets: ISecretStatus },
): SectionStatusBadge | null {
  const { config, connections, secrets } = ctx;
  const plugins = obj(config.plugins);
  switch (id) {
    case 'channel_tg': {
      const count = rows(config.sources).length;
      const ok = connections.telegram?.status === 'connected';
      if (ok) return { text: `${count} 条规则 · 已连接`, tone: 'ok' };
      if (count > 0 || secrets.telegram_api_id?.set) return { text: `${count} 条规则`, tone: 'warn' };
      return { text: '未配置', tone: 'off' };
    }
    case 'channel_bt': {
      const ws = obj(plugins.web_sources);
      if (ws.enabled === true) return { text: webSourcesFlowNote(ws) ?? '已开启', tone: 'ok' };
      return { text: '未开启', tone: 'off' };
    }
    case 'channel_yysub': {
      const yy = obj(config.yysub);
      const hasCookie = Boolean(secrets.yysub_cookie?.set);
      if (yy.enabled === true && hasCookie) return { text: '巡检中', tone: 'ok' };
      if (hasCookie) return { text: '仅搜剧', tone: 'warn' };
      return { text: '未开启', tone: 'off' };
    }
    case 'storage_115': {
      const st = connections.p115?.status;
      if (st === 'connected') return { text: '已连接', tone: 'ok' };
      if (st === 'expired' || st === 'error') return { text: '需重登', tone: 'warn' };
      return { text: '待登录', tone: 'off' };
    }
    case 'rules_quality': {
      const mode = text(obj(config.defaults).approval_mode);
      return { text: mode === 'auto' ? '自动放行' : '人工确认', tone: 'ok' };
    }
    case 'organizer': {
      const enabled = obj(plugins.organizer).enabled !== false;
      return { text: enabled ? '已开启' : '已关闭', tone: enabled ? 'ok' : 'off' };
    }
    case 'local_library': {
      const enabled = obj(plugins.local_library).enabled === true;
      return { text: enabled ? '已开启' : '未开启', tone: enabled ? 'ok' : 'off' };
    }
    case 'ai_tmdb': {
      const aiOk = Boolean(secrets.llm_api_key?.set);
      const tmdbOk = Boolean(secrets.tmdb_api_key?.set);
      if (aiOk && tmdbOk) return { text: 'AI + TMDB', tone: 'ok' };
      if (aiOk || tmdbOk) return { text: aiOk ? '仅 AI' : '仅 TMDB', tone: 'warn' };
      return { text: '未配置', tone: 'off' };
    }
    case 'proxy': {
      const url = text(obj(config.proxy).url).trim();
      return url ? { text: '已配置', tone: 'ok' } : { text: '直连', tone: 'off' };
    }
    default:
      return null;
  }
}
