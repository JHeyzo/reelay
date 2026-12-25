import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { registerHistoryOverlay } from '@/lib/historyOverlay';

const listeners = new Map<string, Set<() => void>>();
let historyState: unknown = {};
const go = vi.fn();
const pushState = vi.fn((next: unknown) => { historyState = next; });
const replaceState = vi.fn((next: unknown) => { historyState = next; });

const fakeWin = {
  history: {
    get state() { return historyState; },
    go,
    pushState,
    replaceState,
  },
  addEventListener(type: string, cb: () => void) {
    if (!listeners.has(type)) listeners.set(type, new Set());
    listeners.get(type)!.add(cb);
  },
  dispatchPopstate() {
    for (const cb of listeners.get('popstate') ?? []) cb();
  },
  setTimeout: (...args: Parameters<typeof setTimeout>) => globalThis.setTimeout(...args),
};

describe('historyOverlay 移动端手势返回栈协调', () => {
  beforeAll(() => {
    vi.stubGlobal('window', fakeWin);
  });

  afterAll(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  beforeEach(() => {
    vi.useFakeTimers();
    historyState = {};
    go.mockClear();
    pushState.mockClear();
    replaceState.mockClear();
  });

  it('关闭抽屉并在同一事件周期立即打开搜片弹窗时，不会触发异步 history.go 误关新弹窗', () => {
    const onSheetBack = vi.fn();
    const onDialogBack = vi.fn();

    const closeSheet = registerHistoryOverlay('sheet-1', onSheetBack);
    expect(pushState).toHaveBeenCalledTimes(1);

    // 模拟在详情抽屉内点「加集数 / 补集」：关闭 Sheet 并同一 tick 打开 SubmitLinkDialog
    closeSheet();
    const closeDialog = registerHistoryOverlay('submit-dialog', onDialogBack);

    expect(replaceState).toHaveBeenCalledTimes(1);
    vi.runAllTimers();
    expect(go).not.toHaveBeenCalled();
    expect(onDialogBack).not.toHaveBeenCalled();

    // 关闭新弹窗后，才真正退回那条历史记录
    closeDialog();
    vi.runAllTimers();
    expect(go).toHaveBeenCalledWith(-1);
  });

  it('用户手势返回触发 popstate 时，只关闭栈顶浮层而不额外调用 history.go', () => {
    const onBack = vi.fn();

    const cleanup = registerHistoryOverlay('sheet-pop', onBack);
    fakeWin.history.replaceState({});
    fakeWin.dispatchPopstate();

    expect(onBack).toHaveBeenCalledTimes(1);
    cleanup();
    vi.runAllTimers();
    expect(go).not.toHaveBeenCalled();
  });
});
