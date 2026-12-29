import { describe, expect, it } from 'vitest';
import { parseKeywordsText, parseSiteConfig, webSourcesFlowNote } from '@/plugins/web_sources/config';

describe('web_sources config helpers', () => {
  it('解析并去重中英文逗号和换行分隔的关键词', () => {
    expect(parseKeywordsText('TC, tc，枪版\nTC\n 预告 ')).toEqual(['TC', '枪版', '预告']);
  });

  it('缺失站点字段时补全默认值并生成流程概览文案', () => {
    const cfg = parseSiteConfig({}, 'demo_site', 'https://example.com');
    expect(cfg).toEqual({
      enabled: true,
      poll_enabled: true,
      search_enabled: true,
      proxy_mode: 'inherit',
      base_url: 'https://example.com',
      media_types: ['movie', 'tv'],
    });
    expect(webSourcesFlowNote({ poll_interval_minutes: 15 })).toBe('按 YAML 自定义站点');
    expect(webSourcesFlowNote({ poll_interval_minutes: 15, sites: { demo: { enabled: true } } })).toBe('1 个站点 · 每 15 分钟轮询');
    expect(webSourcesFlowNote({ poll_interval_minutes: 0, sites: { demo: { enabled: true } } })).toBe('1 个站点 · 仅手动抓取');
  });
});
