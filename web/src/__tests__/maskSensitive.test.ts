import { describe, expect, it } from 'vitest';
import { maskSensitiveValue } from '@/pages/ConfigPage/shared';

describe('maskSensitiveValue', () => {
  it('空字符串保持为空', () => {
    expect(maskSensitiveValue('')).toBe('');
    expect(maskSensitiveValue('   ')).toBe('');
  });

  it('脱敏隐藏 URL 中的主机、认证信息和路径，仅保留协议与端口轮廓', () => {
    expect(maskSensitiveValue('http://192.168.1.10:8096')).toBe('http://••••••••:8096');
    expect(maskSensitiveValue('http://alice@192.168.1.2:7890')).toBe('http://•••@••••••••:7890');
    expect(maskSensitiveValue('https://my-gateway.example.com/v1')).toBe('https://••••••••/•••');
    expect(maskSensitiveValue('socks5h://proxy.internal:1080')).toBe('socks5h://••••••••:1080');
  });

  it('脱敏隐藏机主数字 ID 与用户 UUID', () => {
    expect(maskSensitiveValue('1234')).toBe('••••');
    expect(maskSensitiveValue('123456')).toBe('12••••');
    expect(maskSensitiveValue('7123456789')).toBe('712••••••89');
    expect(maskSensitiveValue('a3b4c5d6e7f890123456')).toBe('a3b••••••56');
  });
});
