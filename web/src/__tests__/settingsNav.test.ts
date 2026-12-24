import { describe, expect, it } from 'vitest';
import { getSectionStatus, resolveRequestedSection } from '@/pages/ConfigPage/settingsNav';

describe('settingsNav 路由兼容与状态摘要', () => {
  it('无参数时返回 null（手机端展示系统分组目录）', () => {
    expect(resolveRequestedSection(new URLSearchParams())).toBeNull();
  });

  it('正确解析新 section 参数并兼容所有旧 tab/channel 链接', () => {
    expect(resolveRequestedSection(new URLSearchParams('section=organizer'))).toBe('organizer');
    expect(resolveRequestedSection(new URLSearchParams('tab=common'))).toBe('storage_115');
    expect(resolveRequestedSection(new URLSearchParams('tab=connections'))).toBe('storage_115');
    expect(resolveRequestedSection(new URLSearchParams('tab=sources'))).toBe('channel_tg');
    expect(resolveRequestedSection(new URLSearchParams('tab=sources&channel=btbtla'))).toBe('channel_bt');
    expect(resolveRequestedSection(new URLSearchParams('tab=sources&channel=yysub'))).toBe('channel_yysub');
    expect(resolveRequestedSection(new URLSearchParams('tab=yysub'))).toBe('channel_yysub');
    expect(resolveRequestedSection(new URLSearchParams('tab=telegram'))).toBe('channel_tg');
    expect(resolveRequestedSection(new URLSearchParams('tab=advanced'))).toBe('rules_quality');
    expect(resolveRequestedSection(new URLSearchParams('tab=services'))).toBe('ai_tmdb');
    expect(resolveRequestedSection(new URLSearchParams('tab=proxy'))).toBe('proxy');
    expect(resolveRequestedSection(new URLSearchParams('tab=system'))).toBe('system');
    expect(resolveRequestedSection(new URLSearchParams('tab=appearance'))).toBe('appearance');
  });

  it('按当前配置和连接状态生成准确的状态胶囊', () => {
    const config = {
      sources: [{ bot: '@chan1' }],
      defaults: { approval_mode: 'manual' },
      yysub: { enabled: true },
      plugins: {
        web_sources: { enabled: true, poll_interval_minutes: 15 },
        organizer: { enabled: true },
        local_library: { enabled: false },
      },
      proxy: { url: 'http://127.0.0.1:7890' },
    };
    const connections = {
      telegram: { configured: true, status: 'connected', label: 'Telegram' },
      p115: { configured: true, status: 'connected', label: '115' },
    };
    const secrets = {
      yysub_cookie: { set: true, label: 'YYSUB Cookie' },
      llm_api_key: { set: true, label: 'AI' },
      tmdb_api_key: { set: true, label: 'TMDB' },
    };

    expect(getSectionStatus('channel_tg', { config, connections, secrets })).toEqual({ text: '1 条规则 · 已连接', tone: 'ok' });
    expect(getSectionStatus('channel_bt', { config, connections, secrets })?.tone).toBe('ok');
    expect(getSectionStatus('channel_yysub', { config, connections, secrets })).toEqual({ text: '巡检中', tone: 'ok' });
    expect(getSectionStatus('storage_115', { config, connections, secrets })).toEqual({ text: '已连接', tone: 'ok' });
    expect(getSectionStatus('organizer', { config, connections, secrets })).toEqual({ text: '已开启', tone: 'ok' });
    expect(getSectionStatus('local_library', { config, connections, secrets })).toEqual({ text: '未开启', tone: 'off' });
    expect(getSectionStatus('ai_tmdb', { config, connections, secrets })).toEqual({ text: 'AI + TMDB', tone: 'ok' });
    expect(getSectionStatus('proxy', { config, connections, secrets })).toEqual({ text: '已配置', tone: 'ok' });
  });
});
