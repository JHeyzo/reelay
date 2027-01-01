import { CheckSquare, CopyPlus, FileVideo, FolderTree, Replace, Square, Trash2 } from 'lucide-react';
import { useState } from 'react';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { sizeText } from '@/lib/format';
import { confirmConflict, type ConflictChoice } from '@/lib/conflict';
import type { IConflictFile, IOrganizeConflict } from '@/lib/types';

function FileRow({ label, file }: { label: string; file: IConflictFile }) {
  return (
    <div className="flex min-w-0 gap-2">
      <FileVideo className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
      <div className="min-w-0 text-[13px] leading-5">
        <div className="text-xs text-muted-foreground">{label}{file.size != null ? ` · ${sizeText(file.size)}` : ''}</div>
        <div className="break-all font-mono text-xs">{file.name ?? '（未知文件名）'}</div>
      </div>
    </div>
  );
}

/** 冲突说明：存放位置与两份文件并列。 */
export function OrganizeConflict({ conflict }: { conflict: IOrganizeConflict }) {
  return (
    <div className="space-y-3 rounded-lg border border-border bg-muted/40 p-3">
      <div className="text-xs text-muted-foreground">
        存放位置 <span className="break-all font-mono text-foreground">{conflict.target_dir}/</span>
      </div>
      <FileRow label="库里已有" file={conflict.existing} />
      <FileRow label="本次转存" file={conflict.incoming} />
    </div>
  );
}

/** 卡片上的处理按钮；执行前用确认弹窗核对文件。 */
export function ConflictButtons({ conflict, busy, onChoose, size = 'sm' }: {
  conflict: IOrganizeConflict; busy: boolean; onChoose: (choice: ConflictChoice) => void; size?: 'sm' | 'default';
}) {
  const choose = async (choice: ConflictChoice) => { if (await confirmConflict(choice, conflict)) onChoose(choice); };
  return (
    <div className="flex flex-wrap gap-2">
      <Button type="button" size={size} disabled={busy} onClick={() => void choose('keep_both')}
        title="两份都保留，本次这份按分部/版本标签改名区分">
        <CopyPlus />保留两份
      </Button>
      <Button type="button" size={size} variant="outline" disabled={busy} onClick={() => void choose('skip')}
        title="保留库里的文件，删除本次转存的这份" className="text-destructive-ink">
        <Trash2 />删除转存文件
      </Button>
      <Button type="button" size={size} disabled={busy} onClick={() => void choose('replace')}
        title="删除库里的文件，换成本次转存的这份">
        <Replace />覆盖保存
      </Button>
    </div>
  );
}

export interface ConflictApplyOptions {
  applyAll?: boolean;
  includeSameWork?: boolean;
}

/**
 * 有整理冲突时的「重新整理」：先选怎么处理——保留两份（分部/版本命名去重）、
 * 删除本次转存的文件、覆盖保存，或者按当前设置重新规划位置（弹窗显示新位置）。
 * 弹窗里已列出两份文件，选择即执行，不再二次确认。
 */
export function ConflictDialog({
  conflict,
  open,
  onOpenChange,
  onChoose,
  canReplan,
  isMultiEpisode = false,
  siblingConflictCount = 0,
}: {
  conflict: IOrganizeConflict;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** undefined 表示不处理冲突、按当前设置重新整理。 */
  onChoose: (choice: ConflictChoice | undefined, opts?: ConflictApplyOptions) => void;
  /** 服务端是否允许不带选择的重新整理。 */
  canReplan: boolean;
  /** 本任务包含多集（用于展示默认勾选的「同时应用到本任务其余冲突集」）。 */
  isMultiEpisode?: boolean;
  /** 同作品还有多少条其他待处理冲突任务。 */
  siblingConflictCount?: number;
}) {
  const showBatch = isMultiEpisode || siblingConflictCount > 0;
  const [prevOpen, setPrevOpen] = useState(open);
  const [applyBatch, setApplyBatch] = useState(true);
  if (open !== prevOpen) {
    setPrevOpen(open);
    if (open) setApplyBatch(true);
  }

  const pick = (choice: ConflictChoice | undefined) => {
    onOpenChange(false);
    if (!choice) {
      onChoose(undefined);
      return;
    }
    onChoose(choice, showBatch && applyBatch ? {
      applyAll: true,
      includeSameWork: siblingConflictCount > 0,
    } : undefined);
  };

  const batchLabel = siblingConflictCount > 0
    ? (isMultiEpisode
      ? `同时应用到本任务其余集及另 ${siblingConflictCount} 条同剧冲突`
      : `一并应用到本剧全部 ${siblingConflictCount + 1} 处冲突`)
    : '同时应用到本任务其余冲突集';

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent placement="bottom" className="gap-4 p-5 sm:max-w-lg">
        <DialogHeader className="text-left">
          <DialogTitle className="font-serif text-base font-bold">库里已有同一份资源</DialogTitle>
          <DialogDescription className="text-[13px] leading-5">
            整理到的位置已经有这一集（或这部电影）的文件。分部/多版本可以保留两份并存；删除或覆盖会把一份移进 115 回收站。
          </DialogDescription>
        </DialogHeader>
        <OrganizeConflict conflict={conflict} />
        {showBatch ? (
          <button
            type="button"
            onClick={() => setApplyBatch((v) => !v)}
            className="press flex w-full items-center gap-2 rounded-lg border border-primary/35 bg-primary/8 px-3 py-2 text-left text-xs font-medium text-foreground transition-colors hover:bg-primary/12"
          >
            {applyBatch
              ? <CheckSquare className="size-4 shrink-0 text-primary-ink" />
              : <Square className="size-4 shrink-0 text-faint" />}
            <span>{batchLabel}</span>
          </button>
        ) : null}
        {canReplan ? (
          <p className="text-xs leading-5 text-muted-foreground">
            {conflict.replan_target_name && conflict.replan_target_name !== conflict.target_name
              ? <>按当前命名重新规划会落到 <span className="break-all font-mono text-foreground">{conflict.replan_target_dir}/{conflict.replan_target_name}</span>，与库里那份并存。</>
              : '也可以按当前设置重新规划位置；新位置仍然冲突时会再请你选择。'}
          </p>
        ) : null}
        <DialogFooter className="gap-2 sm:justify-between">
          {canReplan ? (
            <Button variant="ghost" onClick={() => pick(undefined)}><FolderTree />按当前设置重新规划</Button>
          ) : <span />}
          <div className="flex flex-col-reverse gap-2 sm:flex-row">
            <Button variant="outline" className="text-destructive-ink" onClick={() => pick('skip')}><Trash2 />删除转存文件</Button>
            <Button variant="destructive" onClick={() => pick('replace')}><Replace />覆盖保存</Button>
            <Button onClick={() => pick('keep_both')}><CopyPlus />保留两份</Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
