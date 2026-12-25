/** 场景预设档位引擎与统一渠道规则读写工具：把细碎 YAML 参数折叠为 4 个一目了然的场景档位。 */
import { obj, rows, text, type Obj } from '@/lib/values';
import { sourceBots } from './shared';

export type StrategyPresetId = 'conservative' | 'smart_auto' | 'only_4k' | 'subs_only';

export interface StrategyPreset {
  id: StrategyPresetId;
  label: string;
  shortDesc: string;
  detail: string;
}

export const STRATEGY_PRESETS: StrategyPreset[] = [
  {
    id: 'conservative',
    label: '保守人工',
    shortDesc: '全部进审片确认',
    detail: '所有新抓到的资源都进入「审片」，等你点头后再存进 115，最稳妥。',
  },
  {
    id: 'smart_auto',
    label: '智能自动',
    shortDesc: '准的自动收',
    detail: 'TG 频道高置信度资源与全部追剧更新自动入库；BT影视 / YYSUB 全站新片及拿不准的仍交到「审片」给你确认。',
  },
  {
    id: 'only_4k',
    label: '只收 4K',
    shortDesc: '优先高画质洗版',
    detail: '自动偏好 4K/HDR 与中文字幕，已有低画质版本时优先升级洗版。',
  },
  {
    id: 'subs_only',
    label: '仅追剧',
    shortDesc: '只收在追剧集',
    detail: '只处理「影库 → 追剧」里正在追的剧集新集，其余资源全部静音。',
  },
];

/** 从当前配置反推匹配的场景预设；若用户手动微调过特殊组合则返回 custom。 */
export function detectStrategyPreset(config: Obj): StrategyPresetId | 'custom' {
  const defaults = obj(config.defaults);
  const approval = text(defaults.approval_mode) || 'manual';
  const subsOnly = defaults.subscriptions_only === true;
  const release = obj(config.release);
  const organizer = obj(obj(config.plugins).organizer);

  if (subsOnly) return 'subs_only';
  if (approval === 'manual') return 'conservative';
  if (approval === 'auto') {
    if (text(release.hdr) === 'prefer' && text(organizer.conflict) === 'upgrade') {
      return 'only_4k';
    }
    return 'smart_auto';
  }
  return 'custom';
}

/** 构造切到指定场景预设所需提交的最小配置块（用于即时保存）。 */
export function buildPresetSections(config: Obj, preset: StrategyPresetId): Record<string, unknown> {
  const defaults = { ...obj(config.defaults) };
  const release = { ...obj(config.release) };
  const plugins = { ...obj(config.plugins) };
  const organizer = { ...obj(plugins.organizer) };

  if (preset === 'conservative') {
    return {
      defaults: {
        ...defaults,
        approval_mode: 'manual',
        subscriptions_only: false,
        decision: text(defaults.decision) === 'llm' ? 'llm' : 'subscription',
      },
    };
  }
  if (preset === 'smart_auto') {
    const next: Record<string, unknown> = {
      defaults: {
        ...defaults,
        approval_mode: 'auto',
        subscriptions_only: false,
        decision: text(defaults.decision) === 'llm' ? 'llm' : 'subscription',
      },
    };
    if (text(release.hdr) === 'prefer' && text(organizer.conflict) === 'upgrade') {
      next.release = { ...release, hdr: 'any' };
      next.plugins = { ...plugins, organizer: { ...organizer, conflict: 'manual' } };
    }
    return next;
  }
  if (preset === 'only_4k') {
    return {
      defaults: {
        ...defaults,
        approval_mode: 'auto',
        subscriptions_only: false,
        decision: text(defaults.decision) === 'llm' ? 'llm' : 'subscription',
      },
      release: {
        ...release,
        prefer_subtitles: Array.isArray(release.prefer_subtitles) && release.prefer_subtitles.length
          ? release.prefer_subtitles
          : ['chs', 'cht'],
        hdr: 'prefer',
      },
      plugins: {
        ...plugins,
        organizer: {
          ...organizer,
          conflict: 'upgrade',
        },
      },
    };
  }
  return {
    defaults: {
      ...defaults,
      approval_mode: 'auto',
      subscriptions_only: true,
      decision: 'subscription',
    },
  };
}

export type ChannelOverrideMode = 'inherit' | 'manual' | 'auto';

export interface ChannelRuleSummary {
  mode: ChannelOverrideMode;
  saveTo: string;
}

/** 读取某个内置网页渠道（如 btbtla / yysub）在 sources 中的专属覆盖设置。 */
export function getChannelRule(config: Obj, channelKey: 'btbtla' | 'yysub'): ChannelRuleSummary {
  const list = rows(config.sources);
  const found = list.find((item) => sourceBots(item).some((b) => b.toLowerCase() === channelKey));
  if (!found) return { mode: 'inherit', saveTo: '' };
  const rawMode = text(found.approval_mode);
  const mode: ChannelOverrideMode = rawMode === 'manual' || rawMode === 'auto' ? rawMode : 'inherit';
  return { mode, saveTo: text(found.save_to) };
}

/** 写回某个内置网页渠道的专属处理方式与保存目录，自动维护 sources 列表，避免用户手动切到 Telegram 页面配规则。 */
export function upsertChannelRule(
  config: Obj,
  channelKey: 'btbtla' | 'yysub',
  patch: Partial<ChannelRuleSummary>,
): Obj[] {
  const list = rows(config.sources).map((item) => ({ ...item }));
  const idx = list.findIndex((item) => sourceBots(item).some((b) => b.toLowerCase() === channelKey));
  const current = getChannelRule(config, channelKey);
  const next: ChannelRuleSummary = { ...current, ...patch };

  if (idx >= 0) {
    const target = { ...list[idx] };
    if (next.mode === 'inherit') delete target.approval_mode;
    else target.approval_mode = next.mode;

    if (!next.saveTo) delete target.save_to;
    else target.save_to = next.saveTo;

    // 仅当该规则专属于当前渠道且没有任何覆盖项时清理空条目
    const bots = sourceBots(target);
    const otherKeys = Object.keys(target).filter((k) => k !== 'bot' && target[k] !== undefined && target[k] !== '');
    if (bots.length === 1 && bots[0].toLowerCase() === channelKey && otherKeys.length === 0) {
      list.splice(idx, 1);
    } else {
      list[idx] = target;
    }
    return list;
  }

  if (next.mode === 'inherit' && !next.saveTo) return list;
  const created: Obj = { bot: channelKey };
  if (next.mode !== 'inherit') created.approval_mode = next.mode;
  if (next.saveTo) created.save_to = next.saveTo;
  return [...list, created];
}

/** 判断某条 source 规则是否属于内置网页渠道（btbtla / yysub），用于在 Telegram 频道列表中自动剥离。 */
export function isWebChannelOnlyRule(source: Obj): boolean {
  const bots = sourceBots(source);
  return bots.length > 0 && bots.every((b) => {
    const lower = b.toLowerCase();
    return lower === 'btbtla' || lower === 'yysub';
  });
}

/** 统计纯 Telegram 监听频道数量（不包含 btbtla / yysub 规则）。 */
export function countTelegramChannels(config: Obj): number {
  return rows(config.sources)
    .filter((s) => !isWebChannelOnlyRule(s))
    .reduce((acc, s) => acc + Math.max(1, sourceBots(s).length), 0);
}
