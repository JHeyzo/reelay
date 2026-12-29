import { describe, expect, it } from 'vitest';
import { friendlySourceName, posterUrl, rawSourceTitle } from './format';

describe('source label helpers', () => {
  it('maps channel ids to friendly source names', () => {
    expect(friendlySourceName('demo_site')).toBe('demo_site');
    expect(friendlySourceName('web:demo_site')).toBe('demo_site');
    expect(friendlySourceName('web_sources:demo_site')).toBe('demo_site');
    expect(friendlySourceName('手动提交')).toBe('手动提交');
    expect(friendlySourceName('telegram:@movie')).toBe('@movie');
  });

  it('builds dynamic raw message section titles without hardcoding Telegram', () => {
    expect(rawSourceTitle('demo_site')).toBe('demo_site 原始信息');
    expect(rawSourceTitle('demo_site', true)).toBe('demo_site 原始信息节选');
    expect(rawSourceTitle('web:demo_site')).toBe('demo_site 原始信息');
    expect(rawSourceTitle('手动提交')).toBe('手动提交内容');
    expect(rawSourceTitle('@movie_channel')).toBe('Telegram 原始消息');
    expect(rawSourceTitle('telegram:@movie', true)).toBe('Telegram 原始消息节选');
  });

  it('passes through full external poster URLs alongside TMDB relative paths', () => {
    expect(posterUrl('https://cdn.example.com/poster.webp')).toBe('https://cdn.example.com/poster.webp');
    expect(posterUrl('/abc.jpg', 'w342')).toBe('https://image.tmdb.org/t/p/w342/abc.jpg');
    expect(posterUrl(null)).toBeNull();
  });
});
