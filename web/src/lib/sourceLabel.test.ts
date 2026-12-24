import { describe, expect, it } from 'vitest';
import { friendlySourceName, rawSourceTitle } from './format';

describe('source label helpers', () => {
  it('maps channel ids to friendly source names', () => {
    expect(friendlySourceName('yysub')).toBe('YYSUB');
    expect(friendlySourceName('btbtla')).toBe('BT影视');
    expect(friendlySourceName('web:btbtla')).toBe('BT影视');
    expect(friendlySourceName('手动提交')).toBe('手动提交');
    expect(friendlySourceName('telegram:@movie')).toBe('@movie');
  });

  it('builds dynamic raw message section titles without hardcoding Telegram', () => {
    expect(rawSourceTitle('yysub')).toBe('YYSUB 原始信息');
    expect(rawSourceTitle('yysub', true)).toBe('YYSUB 原始信息节选');
    expect(rawSourceTitle('btbtla')).toBe('BT影视 原始信息');
    expect(rawSourceTitle('手动提交')).toBe('手动提交内容');
    expect(rawSourceTitle('@movie_channel')).toBe('Telegram 原始消息');
    expect(rawSourceTitle('telegram:@movie', true)).toBe('Telegram 原始消息节选');
  });
});
