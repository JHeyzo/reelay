/**
 * 统一的移动端手势返回浮层历史栈管理器（Sheet 抽屉与 SubmitLinkDialog 共用）。
 *
 * 解决的问题：
 * 之前 Sheet 与 SubmitLinkDialog 各自独立调用 history.pushState / history.back()，
 * 当用户在详情抽屉里点「加集数 / 补集」或「换源重搜」时，会同时关闭 Sheet 并打开 SubmitLinkDialog；
 * Sheet 卸载时异步触发的 history.back() 会把刚打开的 SubmitLinkDialog 一起误关。
 *
 * 现在的机制：
 * - 所有打开的浮层登记在同一个内存栈中；
 * - 浮层关闭时延迟到下一个微任务再执行 history.back()：如果同一事件周期内立刻有新浮层打开，
 *   直接取消待执行的 back() 并就地复用历史栈顶，零冲突且完整保留手机侧滑返回关闭浮层的体验。
 */

interface OverlayEntry {
  id: string;
  onBack: () => void;
}

const OVERLAY_KEY = '__reelayOverlay';
const stack: OverlayEntry[] = [];
let pendingBacks = 0;
let flushTimer: number | null = null;
let listenerBound = false;

function ensureListener() {
  if (listenerBound || typeof window === 'undefined') return;
  listenerBound = true;
  window.addEventListener('popstate', () => {
    const top = stack[stack.length - 1];
    if (!top) return;
    const state = window.history.state as Record<string, unknown> | null;
    if (state?.[OVERLAY_KEY] !== top.id) {
      stack.pop();
      top.onBack();
    }
  });
}

function scheduleBack() {
  if (typeof window === 'undefined') return;
  pendingBacks += 1;
  if (flushTimer !== null) return;
  flushTimer = window.setTimeout(() => {
    flushTimer = null;
    const count = pendingBacks;
    pendingBacks = 0;
    if (count > 0) {
      window.history.go(-count);
    }
  }, 0);
}

/** 登记一个浮层：压入（或在刚关闭旧浮层时就地替换）历史记录；返回注销函数。 */
export function registerHistoryOverlay(id: string, onBack: () => void): () => void {
  if (typeof window === 'undefined') return () => undefined;
  ensureListener();

  const existingIdx = stack.findIndex((item) => item.id === id);
  if (existingIdx >= 0) {
    stack[existingIdx] = { id, onBack };
  } else {
    stack.push({ id, onBack });
    const baseState = (window.history.state && typeof window.history.state === 'object')
      ? (window.history.state as Record<string, unknown>)
      : {};
    try {
      if (pendingBacks > 0) {
        // 刚关闭了一个浮层、同一时刻立刻切到新浮层：抵消一次待退回并就地替换栈顶，避免异步 back() 误关新弹窗
        pendingBacks -= 1;
        window.history.replaceState({ ...baseState, [OVERLAY_KEY]: id }, '');
      } else {
        window.history.pushState({ ...baseState, [OVERLAY_KEY]: id }, '');
      }
    } catch {
      // 某些受限环境不允许 pushState，不影响弹窗正常使用
    }
  }

  return () => {
    const idx = stack.findIndex((item) => item.id === id);
    if (idx === -1) return; // 已经被 popstate 手势返回消费掉了，不需要再退
    stack.splice(idx, 1);
    const state = window.history.state as Record<string, unknown> | null;
    if (state?.[OVERLAY_KEY] === id) {
      scheduleBack();
    }
  };
}
