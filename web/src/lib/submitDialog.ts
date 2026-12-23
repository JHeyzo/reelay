/** 全局「添加资源 / YYSUB 搜剧」弹窗事件总线，让顶栏、设置页、命令面板与空状态共用同一份弹窗实例。 */
export interface SubmitDialogRequest {
  tab?: 'paste' | 'yysub';
  query?: string;
}

type Listener = (req: SubmitDialogRequest) => void;
const listeners = new Set<Listener>();

export function openSubmitDialog(req: SubmitDialogRequest = {}): void {
  for (const fn of listeners) fn(req);
}

export function subscribeSubmitDialog(fn: Listener): () => void {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
}
