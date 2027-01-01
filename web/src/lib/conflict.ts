/** 整理冲突的人工处理：保留两份（分部/版本命名去重）/ 删除本次转存的文件 / 覆盖保存。 */
import { confirmDialog } from './confirm';
import type { IOrganizeConflict, ITransferPartial } from './types';

export type ConflictChoice = 'keep_both' | 'skip' | 'replace';

export const CONFLICT_DONE: Record<ConflictChoice, string> = {
  keep_both: '已排队：保留两份',
  skip: '已排队：删除本次转存的文件',
  replace: '已排队：覆盖保存',
};

/** 删除/覆盖都会把一份文件移进 115 回收站，执行前确认；保留两份不删文件，确认文案不同。 */
export function confirmConflict(choice: ConflictChoice, conflict: IOrganizeConflict): Promise<boolean> {
  const existing = conflict.existing.name ?? '（未知文件名）';
  const incoming = conflict.incoming.name ?? '（未知文件名）';
  return confirmDialog(choice === 'keep_both' ? {
    title: '保留两份？',
    description: '两份都留在库里，本次这份按分部/版本标签改名区分，不删除任何文件。',
    details: [{ label: '库里已有', value: existing }, { label: '本次转存', value: incoming }],
    confirmText: '保留两份',
  } : choice === 'skip' ? {
    title: '删除本次转存的文件？',
    description: '保留库里原有的文件，本次转存的这份移进 115 回收站。',
    details: [{ label: '保留', value: existing }, { label: '删除', value: incoming }],
    confirmText: '删除转存文件',
    destructive: true,
  } : {
    title: '覆盖库里的文件？',
    description: '本次转存的文件按命名规则放进库里，原有的那份移进 115 回收站。',
    details: [{ label: '删除', value: existing }, { label: '换成', value: incoming }],
    confirmText: '覆盖保存',
    destructive: true,
  });
}

/** 取消任务：停止 115 云下载，将暂存目录连同已到文件移进 115 回收站，任务改为忽略。 */
export function confirmAbandon(title: string | null | undefined, partial?: ITransferPartial | null): Promise<boolean> {
  return confirmDialog({
    title: `取消《${title ?? '这条资源'}》的任务？`,
    description: '将停止 115 云下载并把独占暂存目录（含已下载文件）移入 115 回收站，不影响影库已入库成品。',
    details: partial ? [{ label: '已到', value: `${partial.landed} / ${partial.expected} 个文件` },
      { label: '没到', value: partial.missing.join('\n') }] : undefined,
    confirmText: '确认取消任务',
    destructive: true,
  });
}
