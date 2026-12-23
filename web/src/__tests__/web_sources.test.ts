import { describe, expect, it } from 'vitest';
import { parseKeywordsText, parseSiteConfig, webSourcesFlowNote } from '@/plugins/web_sources/config';

describe('web_sources config helpers', () => {
  it('解析并去重中英文逗号和换行分隔的关键词', () => {
    expect(parseKeywordsText('TC, tc，枪版\nTC\n 预告 ')).toEqual(['TC', '枪版', '预告']);
  });

  it('缺失站点字段时补全默认值并生成流程概览文案', () => {
    const cfg = parseSiteConfig({}, 'btbtla', 'https://www.btbtla.com');
    expect(cfg).toEqual({
      enabled: true,
      base_url: 'https://www.btbtla.com',
      media_types: ['movie', 'tv'],
    });
    expect(webSourcesFlowNote({ poll_interval_minutes: 15 })).toBe('btbtla · 每 15 分钟轮询');
    expect(webSourcesFlowNote({ poll_interval_minutes: 0 })).toBe('btbtla · 仅手动抓取');
    expect(webSourcesFlowNote({ sites: { btbtla: { enabled: false } } })).toBe('未启用任何站点');
  });
});
