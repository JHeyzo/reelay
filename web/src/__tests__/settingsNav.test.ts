import { describe, expect, it } from 'vitest';
import { formatAlertText } from '@/lib/format';
import {
  buildPresetSections,
  countTelegramChannels,
  detectStrategyPreset,
  getChannelRule,
  isWebChannelOnlyRule,
  upsertChannelRule,
} from '@/pages/ConfigPage/presets';
import {
  getSectionStatus,
  resolveP115Status,
  resolveRequestedSection,
  resolveWebSourcesCounts,
} from '@/pages/ConfigPage/settingsNav';

describe('settingsNav 路由兼容与状态计算', () => {
  it('无参数时返回 null（移动端显示极简总控首页，桌面端回落默认分组）', () => {
    expect(resolveRequestedSection(new URLSearchParams())).toBeNull();
  });

  it('兼容所有历史 ?tab= 与 ?channel= 与 ?section= 跳转链接', () => {
    expect(resolveRequestedSection(new URLSearchParams('tab=sources'))).toBe('channel_tg');
    expect(resolveRequestedSection(new URLSearchParams('tab=channels&channel=btbtla'))).toBe('channel_bt');
    expect(resolveRequestedSection(new URLSearchParams('tab=channels&channel=yysub'))).toBe('ext:yysub');
    expect(resolveRequestedSection(new URLSearchParams('tab=telegram'))).toBe('channel_tg');
    expect(resolveRequestedSection(new URLSearchParams('tab=yysub'))).toBe('ext:yysub');
    expect(resolveRequestedSection(new URLSearchParams('tab=connections'))).toBe('storage_115');
    expect(resolveRequestedSection(new URLSearchParams('tab=common'))).toBe('storage_115');
    expect(resolveRequestedSection(new URLSearchParams('tab=media_server'))).toBe('media_server');
    expect(resolveRequestedSection(new URLSearchParams('tab=services'))).toBe('ai_proxy');
    expect(resolveRequestedSection(new URLSearchParams('tab=proxy'))).toBe('ai_proxy');
    expect(resolveRequestedSection(new URLSearchParams('tab=advanced'))).toBe('appearance_system');
    expect(resolveRequestedSection(new URLSearchParams('tab=appearance'))).toBe('appearance_system');
    expect(resolveRequestedSection(new URLSearchParams('tab=system'))).toBe('appearance_system');
    expect(resolveRequestedSection(new URLSearchParams('section=local_library'))).toBe('organizer');
    expect(resolveRequestedSection(new URLSearchParams('section=advanced_system'))).toBe('appearance_system');
    expect(resolveRequestedSection(new URLSearchParams('section=rules'))).toBe('appearance_system');
    expect(resolveRequestedSection(new URLSearchParams('section=media_server'))).toBe('media_server');
    expect(resolveRequestedSection(new URLSearchParams('section=ai_proxy'))).toBe('ai_proxy');
    expect(resolveRequestedSection(new URLSearchParams('section=channel_bt'))).toBe('channel_bt');
    expect(resolveRequestedSection(new URLSearchParams('section=ext:yysub'))).toBe('ext:yysub');
  });

  it('正确识别 115 后端 AuthState.ACTIVE(active) 等各类连接状态', () => {
    expect(resolveP115Status({ status: 'active', configured: true })).toEqual({ label: '已连接', tone: 'ok' });
    expect(resolveP115Status({ status: 'connected', configured: true })).toEqual({ label: '已连接', tone: 'ok' });
    expect(resolveP115Status({ status: 'unverified', configured: true })).toEqual({ label: '已登录', tone: 'ok' });
    expect(resolveP115Status({ status: 'expired', configured: true })).toEqual({ label: '凭证已失效', tone: 'warn' });
    expect(resolveP115Status({ status: 'not_configured', configured: false })).toEqual({ label: '待登录', tone: 'warn' });
  });

  it('正确计算资源渠道真实站点数、外部插件、网盘与外部服务状态徽章', () => {
    const cfg = {
      sources: [{ bot: '@movie_bot' }, { bot: 'btbtla', save_to: '电影' }],
      plugins: {
        web_sources: { enabled: true, sites: { site_a: { enabled: true } } },
        yysub: { enabled: true },
        organizer: { enabled: true },
        local_library: { enabled: true },
      },
      save_dirs: { 电影: '1001' },
      media_server: { enabled: true, type: 'jellyfin', base_url: 'http://192.168.1.2:8096' },
      proxy: { url: 'http://127.0.0.1:7890' },
      defaults: { approval_mode: 'auto' },
    };
    const secrets = {
      tg_api_id: { set: true, label: 'API ID' },
      tg_api_hash: { set: true, label: 'API Hash' },
      yysub_cookie: { set: true, label: 'YYSUB Cookie' },
      media_server_api_key: { set: true, label: 'API Key' },
      llm_api_key: { set: true, label: 'LLM Key' },
    };
    const catalog = {
      providers: {},
      hooks: [],
      events: [
        {
          name: 'web_sources',
          kind: 'event' as const,
          slot: 'on_daily',
          label: '网页资源站',
          description: '',
          enabled: true,
          order: null,
          fields: [],
          config_section: 'plugins.web_sources',
          unsupported_storage: [],
          summary: { total: 4, enabled: 4, poll_enabled: 2, search_enabled: 4 },
        },
        {
          name: 'yysub',
          kind: 'event' as const,
          slot: 'on_daily',
          label: 'YYSUB',
          description: '',
          enabled: true,
          order: null,
          external: true,
          category: 'media_source',
          fields: [],
          secrets: [{ key: 'yysub_cookie', label: 'Cookie' }],
          config_section: 'plugins.yysub',
          unsupported_storage: [],
        },
      ],
    };
    const p115Active = { status: 'active', configured: true };
    expect(resolveWebSourcesCounts(cfg, catalog)).toEqual({ total: 4, enabled: 4 });
    expect(getSectionStatus('channel_tg', cfg, secrets, p115Active, catalog)).toEqual({ label: '1 个频道', tone: 'ok' });
    expect(getSectionStatus('channel_bt', cfg, secrets, p115Active, catalog)).toEqual({ label: '4 个站点', tone: 'ok' });
    expect(getSectionStatus('ext:yysub', cfg, secrets, p115Active, catalog)).toEqual({ label: '已开启', tone: 'ok' });
    expect(getSectionStatus('storage_115', cfg, secrets, p115Active, catalog)).toEqual({ label: '已连接 · 1 目录', tone: 'ok' });
    expect(getSectionStatus('organizer', cfg, secrets, p115Active, catalog)).toEqual({ label: '整理 + 去重', tone: 'ok' });
    expect(getSectionStatus('media_server', cfg, secrets, p115Active, catalog)).toEqual({ label: 'Jellyfin 已接入', tone: 'ok' });
    expect(getSectionStatus('ai_proxy', cfg, secrets, p115Active, catalog)).toEqual({ label: 'AI/代理 已配', tone: 'ok' });
  });

  it('按浏览器本地时区改写风控冷却告警时间，修复容器 UTC 偏差', () => {
    const nowSec = 1_767_000_000;
    const until = nowSec + 600;
    const formatted = formatAlertText(
      { text: '115 触发风控（操作过于频繁），转存与整理已暂停（约 10 分钟后自动继续）', until },
      nowSec,
    );
    expect(formatted).toContain('暂停到 ');
    expect(formatted).toContain('约 10 分钟后自动继续');
  });
});

describe('presets 场景预设与统一渠道规则', () => {
  it('4 档场景预设可双向构建与反推', () => {
    const base = { defaults: { approval_mode: 'manual' }, release: {}, plugins: { organizer: {} } };

    for (const preset of ['conservative', 'smart_auto', 'only_4k', 'subs_only'] as const) {
      const patch = buildPresetSections(base, preset);
      const merged = { ...base, ...patch };
      expect(detectStrategyPreset(merged)).toBe(preset);
    }
  });

  it('网页渠道规则写入与清理不影响 Telegram 频道列表', () => {
    const cfg = { sources: [{ bot: '@tg_a' }] };
    const afterAdd = upsertChannelRule(cfg, 'btbtla', { mode: 'auto', saveTo: '电影' });
    expect(afterAdd).toHaveLength(2);
    expect(getChannelRule({ sources: afterAdd }, 'btbtla')).toEqual({ mode: 'auto', saveTo: '电影' });
    expect(isWebChannelOnlyRule(afterAdd[1])).toBe(true);
    expect(countTelegramChannels({ sources: afterAdd })).toBe(1);

    const afterClear = upsertChannelRule({ sources: afterAdd }, 'btbtla', { mode: 'inherit', saveTo: '' });
    expect(afterClear).toHaveLength(1);
    expect(afterClear[0]).toEqual({ bot: '@tg_a' });
  });
});
