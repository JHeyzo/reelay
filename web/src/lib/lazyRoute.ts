import { lazy, type ComponentType, type LazyExoticComponent } from 'react';

const RELOAD_GUARD_KEY = 'reelay:chunk_reload_at';
const RELOAD_COOLDOWN_MS = 15_000;

function isChunkLoadError(err: unknown): boolean {
  const msg = err instanceof Error ? err.message : String(err ?? '');
  return (
    /Failed to fetch dynamically imported module/i.test(msg)
    || /Importing a module script failed/i.test(msg)
    || /Loading chunk [\d\w-]+ failed/i.test(msg)
    || /ChunkLoadError/i.test(msg)
    || /error loading dynamically imported module/i.test(msg)
  );
}

/** 升级 Docker 镜像后旧标签页可能持有过期 chunk 哈希：15 秒冷却内自动整页刷新一次以拉取最新 index.html。 */
export function tryRecoverStaleChunk(): boolean {
  if (typeof window === 'undefined') return false;
  try {
    const last = Number(window.sessionStorage.getItem(RELOAD_GUARD_KEY) || '0');
    const now = Date.now();
    if (now - last < RELOAD_COOLDOWN_MS) return false;
    window.sessionStorage.setItem(RELOAD_GUARD_KEY, String(now));
    window.location.reload();
    return true;
  } catch {
    return false;
  }
}

let preloadListenerBound = false;

/** 监听 Vite 原生 preload 失败事件，自动恢复旧页面点击懒加载路由时的 404 断链。 */
export function bindChunkPreloadRecovery(): void {
  if (preloadListenerBound || typeof window === 'undefined') return;
  preloadListenerBound = true;
  window.addEventListener('vite:preloadError', (event) => {
    if (tryRecoverStaleChunk()) {
      event.preventDefault();
    }
  });
}

/** 带陈旧 chunk 自动自愈的 React.lazy 封装（镜像升级后不再出现点击导航卡死或白屏）。 */
export function lazyWithRetry<T extends ComponentType<any>>(
  loader: () => Promise<{ default: T }>,
): LazyExoticComponent<T> {
  return lazy(async () => {
    try {
      return await loader();
    } catch (err) {
      if (isChunkLoadError(err) && tryRecoverStaleChunk()) {
        // 触发刷新期间返回一个永不 resolve 的 Promise，避免在刷新瞬间闪出错误页
        return new Promise<{ default: T }>(() => undefined);
      }
      throw err;
    }
  });
}

const preloaded = new Set<string>();

export function preloadOnce(key: string, loader: () => Promise<unknown>): void {
  if (preloaded.has(key)) return;
  preloaded.add(key);
  void loader().catch(() => {
    preloaded.delete(key);
  });
}
